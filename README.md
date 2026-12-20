# skubaa_hebbhack

An OpenAI agent that sorts tagged items with an SO-101 arm through RUA Cloud.

Every item on the table has an ArUco tag (a small black-and-white square). The
agent finds the tags on the cameras and moves **fragile** items onto the black
mousepad. It leaves everything else where it is. When an item's tag is hidden,
the agent flips the item until the tag shows.

## How it works

Each turn, the loop:

1. reads the arm state and camera images,
2. sends them to the OpenAI model,
3. runs the tool calls the model makes (moves, gripper, tag detection).

The loop repeats until the model stops calling tools, or until it hits a safety
stop or the turn limit.

Tag detection runs in code (OpenCV), not in the model, so "is tag 21 visible?"
gets a reliable answer. Every move is capped to the speeds set in `robot.toml`,
whatever the model asks for.

| File            | What it does                                                        |
| --------------- | ------------------------------------------------------------------- |
| `main.py`       | The agent loop, the default sorting task and the speed caps        |
| `check_tags.py` | Prints the tags each camera sees. Does not move the arm             |
| `tags.py`       | ArUco detection and the `detect_tags` tool                         |
| `config.py`     | Loads and checks `robot.toml`                                      |
| `robot.toml`    | Speeds, timing, cameras, which tag is on which item, sorting zones |

## Setup (once)

You need [uv](https://docs.astral.sh/uv/), the `rua` CLI and `jq`.
Run every command below from the root of this repo. `uv run` installs the
Python packages (`hebbian-rua` from PyPI, OpenAI, OpenCV) on the first run.

```sh
git clone https://github.com/tikimonarch/skubaa_hebbhack.git
cd skubaa_hebbhack
```

1. Sign in to RUA Cloud and check that you can see the arm:
   ```sh
   rua auth login
   rua state
   ```
   `rua state` should show the arm with no faults.
2. Create `.env` in the repo root, holding the OpenAI key. It is git-ignored, so never commit it.
   ```
   OPENAI_API_KEY=sk-...
   ```
3. Check that the camera names match `[tags] cameras` in `robot.toml`:
   ```sh
   rua camera list
   ```
   To add a phone as a camera, run `rua camera invite NAME` and open the link on the phone.

## Before every run: refresh the token

Access tokens last about an hour. Refresh yours in each terminal before running:

```sh
export RUA_API_TOKEN="$(rua auth token --api-url "$RUA_API_URL" | jq -er '.access_token')"
```

If anything says `invalid RUA bearer token`, run this again.

## Testing, step by step

Do the steps in order; each one checks a piece the next relies on. Keep a
second terminal open with `rua stop` typed in. Ctrl+C ends the loop, but only
`rua stop` stops a move already in progress.

### 1. Tag detection (no motion)

Put a few items on the table with their tags facing a camera, then run:

```sh
uv run python check_tags.py
```

Example output:

```
host9_arm9_wrist: no tags
phone_overhead: 21 mug box (fragile)
phone_side: 21 mug box (fragile), 18 pin card (others)
Not seen by any camera: 5 red pocket knife, 22 black mug, 23 parcel, 29 yellow tape roll
```

If a tag you can clearly see is missing, move the camera closer or turn the
item. The agent can only act on what this finds.

### 2. Flip one item

Put the mug box (tag 21) down with its tag hidden from every camera. The run
ends as soon as any camera sees tag 21:

```sh
uv run --env-file .env python main.py \
  "The box in front of the arm has an ArUco tag on one face that no camera can see. Tip it onto another face, then call detect_tags. Repeat until the tag is visible." \
  --find-tag 21 --camera host9_arm9_wrist --camera phone_overhead --camera phone_side
```

Pass: it prints `Tag detected: 21 (mug box) on ...`.

### 3. Sort visible items

Put down the mug box and one non-fragile item, such as the tape, with both tags
visible. With no task given, `main.py` runs the default sort:

```sh
uv run --env-file .env python main.py \
  --camera host9_arm9_wrist --camera phone_overhead --camera phone_side
```

Pass: the mug box ends up on the mousepad and the tape doesn't move.

### 4. Full sort

Put down all the items, with some tags hidden, and run the same command as step 3. The default sort:

1. moves every visible fragile item onto the mousepad and leaves the others alone,
2. then flips items whose tags no camera can see, up to 3 flips each, but only while
   a fragile item is still missing,
3. ends with a summary of what it moved, left alone, or couldn't find.

## Reading the output

```
[turn 3] run_job, detect_tags
  model: Moving the mug box to the mousepad.
  run_job: ...
  detect_tags: {"cameras": [...], "not_seen": [...]}
```

Each turn prints the tools the model called, its text, and the start of each
result. `Stopping: a tool reported a halt...` means the server stopped a move;
check the arm and run `rua state` before trying again.

## Changing things

All in `robot.toml`. Each setting has a comment giving its allowed range.

- **Speed:** `[motion]`. Start slow (about 45 °/s) on the real arm.
- **Model or turn limit:** `[agent]`.
- **New item:** add its tag ID under `[tags.labels]` and put it in a category under `[tags.categories]`.
- **New sorting zone:** add `[sort.zones.CATEGORY]` with a `description`. Categories without a zone are left alone.
- **Exact drop point:** set `position_mm` on a zone. The comment above the zones explains how to measure it.
- **The task itself:** pass your own task as the first argument, or edit `SORT_TASK` in `main.py`.

Other flags: `--arm NAME`, `--no-record`, `--config other.toml`. Run with `--help` to see them all.

## Known limits

- The session is shared: everyone connected sees the same arm, and anyone can stop it.
- The tags are 20 mm. The 320x240 wrist camera only reads them up close; the phones do better.
- The spare tag sheets have duplicate IDs. Keep them out of camera view.
- The black mug's tag is on its bottom, so finding it means flipping a mug. Go slowly.
- Whether an item is already on the mousepad is judged by the model from the images, not by code.
