"""Print the tags each camera sees right now. Read-only: the arm does not move."""

import argparse
import asyncio
import os
from pathlib import Path

from hebbian_rua.client.rua_client import RuaClient

import config as config_file
import tags


async def check(config: dict) -> None:
    tag = config["tags"]
    detector = tags.TagDetector(tag["family"], tag["tag_ids"], tag["ignore_ids"], tag["labels"], tag["category_of"])
    async with RuaClient(bearer_token=os.environ.get("RUA_API_TOKEN")) as server:
        result = await detector.scan(server, tag["cameras"])
    for camera in result["cameras"]:
        if "error" in camera:
            print(f"{camera['camera']}: ERROR {camera['error']}")
            continue
        found = ", ".join(f"{t['id']} {t['item']} ({t['category']})" for t in camera["tags"]) or "no tags"
        print(f"{camera['camera']}: {found}")
    missing = ", ".join(f"{t['id']} {t['item']}" for t in result["not_seen"]) or "none"
    print(f"Not seen by any camera: {missing}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=config_file.DEFAULT_PATH, help="Settings file")
    asyncio.run(check(config_file.load(parser.parse_args().config)))


if __name__ == "__main__":
    main()
