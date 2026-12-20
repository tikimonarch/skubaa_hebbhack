"""Load and validate robot.toml."""

import tomllib
from pathlib import Path

import tags

DEFAULT_PATH = Path(__file__).with_name("robot.toml")

# Field name -> highest allowed value (SO-101 profile limits). Must be above 0.
MOTION_CAPS = {
    "max_joint_speed_degrees_per_second": 143,
    "max_joint_acceleration_degrees_per_second_squared": 286,
    "max_joint_jerk_degrees_per_second_cubed": 4584,
}


def check_range(value, name: str, low: float, high: float | None = None) -> None:
    if value is None:
        return
    if value < low or (high is not None and value > high):
        bound = f"between {low} and {high}" if high is not None else f"at least {low}"
        raise ValueError(f"robot.toml: {name} must be {bound}")


def load(path: Path = DEFAULT_PATH) -> dict:
    config = tomllib.loads(path.read_text())
    motion = config.setdefault("motion", {})
    observation = config.setdefault("observation", {})
    agent = config.setdefault("agent", {})
    tag = config.setdefault("tags", {})
    zones = config.setdefault("sort", {}).setdefault("zones", {})

    for name, high in MOTION_CAPS.items():
        if name in motion and not 0 < motion[name] <= high:
            raise ValueError(f"robot.toml: {name} must be above 0 and at most {high}")
    check_range(motion.get("min_move_seconds"), "min_move_seconds", 0)
    check_range(observation.get("settle_seconds"), "settle_seconds", 0)
    check_range(observation.get("max_model_wait_seconds"), "max_model_wait_seconds", 0, 10)
    check_range(agent.get("max_turns"), "max_turns", 1)
    agent.setdefault("max_turns", 30)
    agent.setdefault("model", "gpt-6.3-astra")

    tag.setdefault("family", "aruco_4x4_50")
    if tag["family"] not in tags.FAMILIES:
        raise ValueError(f"robot.toml: [tags] family must be one of {', '.join(tags.FAMILIES)}")
    if not tag.get("cameras"):
        raise ValueError("robot.toml: set [tags] cameras to one or more camera names")
    tag.setdefault("tag_ids", [])
    tag.setdefault("ignore_ids", [])
    tag.setdefault("stop_on_detect", False)
    tag["labels"] = {int(k): v for k, v in tag.get("labels", {}).items()}

    # [tags.categories] maps category -> IDs; invert it to ID -> category.
    tag["category_of"] = {}
    for category, ids in tag.get("categories", {}).items():
        for tag_id in ids:
            if tag_id in tag["category_of"]:
                raise ValueError(f"robot.toml: tag {tag_id} is in two categories")
            tag["category_of"][tag_id] = category

    for category, zone in zones.items():
        if not zone.get("description"):
            raise ValueError(f"robot.toml: [sort.zones.{category}] needs a description")
        position = zone.get("position_mm")
        if position is not None and len(position) != 3:
            raise ValueError(f"robot.toml: [sort.zones.{category}] position_mm must be [x, y, z]")
    return config
