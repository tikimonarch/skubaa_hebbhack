# my-robot-agent

An OpenAI agent loop that drives an SO-101 arm through RUA Cloud. Each turn it
observes the arm and cameras, asks the model, and runs the tool calls the model makes.
It also detects the ArUco tags on items, so the model can find and sort them.

| File         | What it does                                                    |
| ------------ | --------------------------------------------------------------- |
| `main.py`    | The agent loop, plus the speed and timing caps on every move     |
| `config.py`  | Loads and checks `robot.toml`                                    |
| `tags.py`    | ArUco detection and the `detect_tags` tool                       |
| `robot.toml` | Speed, timing, cameras, tag labels, categories and sorting zones |

## Setup

1. Sign in to RUA Cloud and select the robot (see the cloud quickstart):
   ```sh
   rua auth login
   rua state
   ```
2. Create `.env` holding your OpenAI key. It is git-ignored.
   ```
   OPENAI_API_KEY=sk-...
   ```
3. Check camera names with `rua camera list`, and update `[tags] cameras` in
   `robot.toml` to match. Add a phone camera with `rua camera invite NAME`.

## Run

From the repository root, install dependencies with `uv sync`. Access tokens
expire after about an hour, so refresh yours right before each run:

```sh
export RUA_API_TOKEN="$(rua auth token --api-url "$RUA_API_URL" | jq -er '.access_token')"
```

Sort the tagged items. With no task given, the loop runs the default sort:
1. Every item with a visible tag whose category has a zone (fragile goes to the black mousepad) is moved there.
   Items of other categories stay where they are.
2. Then the items whose tags no camera can see (`not_seen` from `detect_tags`) are
   flipped, up to 3 times each, until their tag shows. Then they are handled as in step 1.
   Flipping stops once every item in a category with a zone has been found.

```sh
uv run --env-file .env python main.py \
  --camera host9_arm9_wrist --camera phone_overhead --camera phone_side
```

Flip an item until its tag shows. The run ends as soon as any camera sees tag 21:

```sh
uv run --env-file .env python main.py \
  "The box in front of the arm has an ArUco tag on one face that no camera can see. Tip it onto another face, then call detect_tags. Repeat until the tag is visible." \
  --find-tag 21 --camera host9_arm9_wrist --camera phone_overhead --camera phone_side
```

Other options: `--arm NAME`, `--no-record`, and `--config other.toml`.
Use `--help` to see them all.

## Notes

- The session is shared. Anyone connected can stop the arm with `rua stop`.
- Tags are 20 mm ArUco 4x4. The 320x240 wrist camera only reads them up close.
- The spare tag sheets have duplicate IDs. Keep them out of camera view.
- Unknown tag IDs are reported as `unknown` / `uncategorized`.
